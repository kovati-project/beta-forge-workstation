// A page added to App.jsx must be added to the smoke tests and the screenshots too.
import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { PAGES } from './pages.js';
import { SHOTS } from '../../tools/screenshots/shots.js';

const app = fs.readFileSync(path.resolve(process.cwd(), 'src/App.jsx'), 'utf8');
const routes = [...app.matchAll(/<Route\s+path="(\/[a-z]+)/g)].map((m) => m[1]);
const topLevel = (route) => '/' + route.split(/[/?]/)[1];

describe('every route of the app', () => {
  it('is found in App.jsx', () => {
    expect(routes.length).toBeGreaterThanOrEqual(13);
  });

  it.each(routes)('%s has a smoke test', (route) => {
    expect(PAGES.some((p) => topLevel(p.route) === route)).toBe(true);
  });

  it.each(routes)('%s is photographed by npm run screenshots', (route) => {
    expect(SHOTS.some((s) => topLevel(s.route) === route)).toBe(true);
  });
});
