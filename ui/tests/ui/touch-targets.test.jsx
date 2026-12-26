// The 24 px rules in tokens.css reach real controls and nothing else: a class
// selector for the switch also hit the caret of a trace row and made every row
// half as high again.
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Toggle } from '../../src/components/Toggle';
import { rules } from '../cssRules.mjs';
import { renderPage } from './helpers.jsx';

const sized = rules('tokens.css')
  .filter((r) => r.decls['min-height'] || r.decls['min-width'])
  .map((r) => r.selector);
const isSized = (element) => sized.some((selector) => element.matches(selector));

describe('touch target rules', () => {
  it('make a switch big enough', () => {
    const { container } = render(<Toggle aria-label="vllm running" />);
    expect(isSized(container.querySelector('label.toggle'))).toBe(true);
  });

  it('leave the caret of a trace row alone', async () => {
    const { container } = await renderPage('/monitor/traces');
    const carets = [...container.querySelectorAll('.trace-row span')];
    expect(carets.map((el) => el.textContent)).toContain('▸');
    expect(carets.filter(isSized)).toEqual([]);
  });
});
