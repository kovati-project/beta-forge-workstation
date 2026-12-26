// captureConsole() is how the page tests notice defects, so it must also see what
// jsdom reports, not only what the app logs (setup.js sends it to the console).
import { expect, it } from 'vitest';
import { captureConsole } from './helpers.jsx';

it('captureConsole sees an error that jsdom reports', () => {
  const con = captureConsole();
  window.alert('not in jsdom');
  expect(con.unexpected()).toHaveLength(1);
  expect(con.unexpected()[0]).toMatch(/Not implemented: window\.alert|Not implemented: Window's alert\(\)/);
});
