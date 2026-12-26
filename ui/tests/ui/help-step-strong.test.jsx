// A <strong> inside a numbered help step was displayed as a block, so a button
// name in mid-sentence split the sentence over three lines. Only a step's title
// (.help-step-title) is a block; jsdom does no layout, so check the markup and
// the display Help.css gives it.
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { cleanup, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';

// Every file in the folder, so a new section is covered without editing this.
const modules = import.meta.glob('../../src/components/help/sections/*.jsx', { eager: true });
const sections = Object.entries(modules).map(([path, module]) => {
  const name = path.split('/').pop().replace('.jsx', '');
  return [name, module[name]];
});

// A title is the very first thing in its step: no element and no text before it.
const opensStep = (el) => el.parentElement.classList.contains('help-step-body')
  && el.parentElement.firstChild === el;

afterEach(cleanup);

describe('help step titles', () => {
  it.each(sections)('%s marks the titles and nothing else', (_name, Section) => {
    // A section can link to a page, and a link needs a router.
    const { container } = render(<MemoryRouter><Section /></MemoryRouter>);
    for (const el of container.querySelectorAll('.help-step-body strong')) {
      expect(el.classList.contains('help-step-title'), el.textContent).toBe(opensStep(el));
    }
  });
});

// Relative to this file, not the working directory: `vitest --root ui` runs
// from the repository root.
const helpCss = resolve(dirname(fileURLToPath(import.meta.url)), '../../src/pages/Help.css');

// The test config drops imported CSS (css: false), so read the file and let
// jsdom apply it.
describe('help step CSS', () => {
  it('displays the title as a block and any other <strong> inline', () => {
    const style = document.createElement('style');
    style.textContent = readFileSync(helpCss, 'utf8');
    document.head.append(style);
    try {
      const { container } = render(
        <ol className="help-steps">
          <li className="help-step">
            <div className="help-step-body">
              <strong className="help-step-title">Title</strong>
              Click <strong>Stop</strong>.
            </div>
          </li>
        </ol>,
      );
      const [title, inline] = container.querySelectorAll('strong');
      expect(getComputedStyle(title).display).toBe('block');
      // jsdom leaves an inline element's display empty when no rule sets it.
      expect(['', 'inline']).toContain(getComputedStyle(inline).display);
    } finally {
      style.remove();
    }
  });
});
