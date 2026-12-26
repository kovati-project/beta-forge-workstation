// Screenshots of every page, for looking at what the tests cannot judge (layout,
// overflow, colours). Opt-in: `npm run screenshots` (not part of `npm test` or CI).
//
// The Vite dev server serves the real UI; a headless Chrome that is ALREADY
// installed (no browser is downloaded) opens it, and every backend request is
// answered by the mock API in tools/mock-api, the one the Vitest page tests use.
// Nothing reaches a real backend.
//
//   CHROME_PATH=/path/to/chrome   which browser (default: google-chrome, chromium ... on PATH)
//   OUT=dir                       where the PNGs go (default tools/screenshots/out, git-ignored)
//   ONLY=monitor,settings         only the shots whose name starts with one of these
//   WIDTHS=1440,900               viewport widths (phones and tablets: 360,390,768,1024)
//   BASE=http://127.0.0.1:5173    use a dev server that is already running
//   PORT=5199                     port for the dev server this script starts
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createMockApi, isApiPath } from '../mock-api/index.js';
import { SHOTS, WIDTHS } from './shots.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const uiDir = path.resolve(here, '../..');

function fail(message) {
  console.error(`screenshots: ${message}`);
  process.exit(2);
}

// ── find a browser ──────────────────────────────────────────────────────────

const CANDIDATES = [
  'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'chrome', 'microsoft-edge',
];
const FIXED_PATHS = [
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
];

function findChrome() {
  const fromEnv = process.env.CHROME_PATH;
  if (fromEnv) {
    if (!fs.existsSync(fromEnv)) fail(`CHROME_PATH=${fromEnv} does not exist`);
    return fromEnv;
  }
  for (const dir of (process.env.PATH || '').split(path.delimiter)) {
    for (const name of CANDIDATES) {
      const file = path.join(dir, name);
      try {
        fs.accessSync(file, fs.constants.X_OK);
        return file;
      } catch { /* not here */ }
    }
  }
  return FIXED_PATHS.find((p) => fs.existsSync(p)) || null;
}

const chromePath = findChrome();
if (!chromePath) {
  fail('no Chrome or Chromium found. Install one, or set CHROME_PATH=/path/to/chrome. '
    + '(This script never downloads a browser.)');
}

let chromium;
try {
  ({ chromium } = await import('playwright-core'));
} catch {
  fail('playwright-core is not installed. It is an optional dependency: run `npm ci` '
    + '(or `npm install playwright-core`) in ui/ and try again.');
}

// ── dev server ──────────────────────────────────────────────────────────────

const PORT = Number(process.env.PORT || 5199);
let BASE = process.env.BASE;
let vite = null;

async function reachable(url) {
  try {
    return (await fetch(url)).ok;
  } catch {
    return false;
  }
}

async function startVite() {
  BASE = `http://127.0.0.1:${PORT}`;
  // CHOKIDAR_USEPOLLING: the file watcher runs out of inotify watches on some hosts
  // and would stop the dev server before it serves anything.
  vite = spawn(process.execPath, [path.join(uiDir, 'node_modules/vite/bin/vite.js'),
    '--host', '127.0.0.1', '--port', String(PORT), '--strictPort'], {
    cwd: uiDir,
    env: { ...process.env, CHOKIDAR_USEPOLLING: '1' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  vite.stdout.on('data', (d) => { log += d; });
  vite.stderr.on('data', (d) => { log += d; });
  vite.on('exit', (code) => { if (code) fail(`the dev server exited (${code}):\n${log}`); });
  for (let i = 0; i < 100; i++) {
    if (await reachable(BASE)) return;
    await new Promise((r) => setTimeout(r, 200));
  }
  fail(`the dev server did not start on ${BASE}:\n${log}`);
}

if (BASE) {
  if (!(await reachable(BASE))) fail(`BASE=${BASE} does not answer`);
} else {
  await startVite();
}

// ── shoot ───────────────────────────────────────────────────────────────────

const OUT = path.resolve(process.env.OUT || path.join(here, 'out'));
fs.mkdirSync(OUT, { recursive: true });
const only = process.env.ONLY ? process.env.ONLY.split(',') : null;
const widths = process.env.WIDTHS ? process.env.WIDTHS.split(',').map(Number) : WIDTHS;

const browser = await chromium.launch({ executablePath: chromePath, headless: true });
const report = [];
let index = 0;

try {
  for (const shot of SHOTS) {
    index += 1;
    if (only && !only.some((o) => shot.name.startsWith(o))) continue;
    for (const width of widths) {
      const api = createMockApi({ mode: shot.mode || 'normal', overrides: shot.overrides });
      const context = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 1 });
      const page = await context.newPage();
      const problems = [];
      // With a healthy backend any console.error is a defect. In the failing states
      // the browser and the app report the failed requests themselves: expected.
      const healthy = (shot.mode || 'normal') === 'normal';
      page.on('console', (m) => {
        if (healthy && m.type() === 'error') problems.push(`console.error: ${m.text().split('\n')[0].slice(0, 200)}`);
      });
      page.on('pageerror', (e) => problems.push(`uncaught: ${e.message.slice(0, 200)}`));
      await page.route((url) => isApiPath(url.pathname), (route) => api.playwright(route));

      // A navigation can fail once for reasons outside the UI (the dev server is
      // still optimising dependencies, the host's network flaps): retry before
      // calling the page broken.
      let rendered = false;
      for (let attempt = 0; attempt < 3 && !rendered; attempt++) {
        try {
          await page.goto(`${BASE}/#${shot.route}`, { waitUntil: 'domcontentloaded' });
          await page.waitForSelector('#root > *', { timeout: 15000 });
          rendered = true;
        } catch { /* try again */ }
      }
      if (!rendered) problems.push('nothing rendered');
      // quiet: no mocked request in flight or made for a while
      let last = -1;
      for (let stable = 0, i = 0; stable < 4 && i < 80; i++) {
        await page.waitForTimeout(100);
        if (api.inflight === 0 && api.calls.length === last) stable += 1;
        else { stable = 0; last = api.calls.length; }
      }
      if (shot.click) {
        await page.click(shot.click).catch(() => problems.push(`could not click ${shot.click}`));
        await page.waitForTimeout(600);
      }
      // steps: [{ click: selector } | { select: selector, value }], in order
      for (const step of shot.steps || []) {
        const target = step.click || step.select;
        const act = step.click ? page.click(step.click) : page.selectOption(step.select, step.value);
        await act.catch(() => problems.push(`could not ${step.click ? 'click' : 'select in'} ${target}`));
        await page.waitForTimeout(400);
      }

      // The shell scrolls inside .main-content: grow the viewport so the picture
      // shows the whole page, not the first screen.
      const need = await page.evaluate(() => {
        const main = document.querySelector('.main-content');
        return main ? Math.ceil(main.scrollHeight + main.getBoundingClientRect().top) : document.documentElement.scrollHeight;
      });
      if (need > 900) {
        await page.setViewportSize({ width, height: Math.min(need + 20, 6000) });
        await page.waitForTimeout(300);
      }
      const layout = await page.evaluate(() => {
        const main = document.querySelector('.main-content');
        // Controls and cells that stick out of the screen or of a parent that clips,
        // with nothing to scroll them back: a phone user cannot reach or read them.
        // The page itself need not scroll sideways for this (a panel clips).
        const cutOff = [];
        for (const el of document.querySelectorAll('a[href], button, input, select, textarea, th, td, h1, h2, h3, label')) {
          const box = el.getBoundingClientRect();
          if (box.width < 2 || box.right < 0 || getComputedStyle(el).visibility === 'hidden'
            || el.closest('.visually-hidden, .skip-link')) continue;
          let out = box.right > document.documentElement.clientWidth + 1 || box.left < -1;
          for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
            const overflow = getComputedStyle(a).overflowX;
            if (/auto|scroll/.test(overflow) && a.scrollWidth > a.clientWidth + 1) { out = false; break; }
            const clip = a.getBoundingClientRect();
            if (/hidden|clip/.test(overflow) && (box.right > clip.right + 1 || box.left < clip.left - 1)) out = true;
          }
          if (out) cutOff.push((el.getAttribute('aria-label') || el.textContent || el.tagName).trim().slice(0, 30));
        }
        return {
          cutOff,
          topbar: document.querySelector('.topbar-page-name')?.textContent || null,
          pageOverflowsX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
          mainOverflowsX: main ? main.scrollWidth > main.clientWidth : null,
        };
      });
      const file = path.join(OUT, `${String(index).padStart(2, '0')}-${shot.name}-${width}.png`);
      await page.screenshot({ path: file });
      report.push({ name: shot.name, width, file, height: need, ...layout, problems: [...new Set(problems)], unmocked: [...new Set(api.unmocked)] });
      await context.close();
    }
  }
} finally {
  await browser.close();
  if (vite) vite.kill();
}

fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(report, null, 2));
let flagged = 0;
for (const r of report) {
  const notes = [
    ...r.problems,
    ...(r.pageOverflowsX ? ['page scrolls sideways'] : []),
    ...(r.mainOverflowsX ? ['content wider than its column'] : []),
    ...(r.cutOff.length ? [`cut off: ${r.cutOff.slice(0, 5).join(', ')}${r.cutOff.length > 5 ? ` (+${r.cutOff.length - 5})` : ''}`] : []),
    ...r.unmocked.map((u) => `request the backend does not serve: ${u}`),
  ];
  if (notes.length) flagged += 1;
  console.log(`${notes.length ? '!' : ' '} ${path.basename(r.file)}${notes.length ? `  <- ${notes.join('; ')}` : ''}`);
}
console.log(`\n${report.length} screenshots in ${OUT} (${flagged} with notes). report.json has the details.`);
