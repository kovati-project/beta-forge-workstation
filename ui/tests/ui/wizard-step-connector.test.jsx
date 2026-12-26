// The line between two steps runs from circle to circle, not through a circle or
// a step name. jsdom does no layout, so these check the rules that place it.
import { describe, expect, it } from 'vitest';
import { style } from '../cssRules.mjs';

const TRAINING = 'components/ProgressIndicator.css';
const SETUP = 'components/setup/ProgressBar.css';

describe('training steps', () => {
  it('draws the line after its step, in the gap, clear of both neighbours', () => {
    const line = style(TRAINING, '.step-connector', '1280');
    const gap = parseFloat(style(TRAINING, '.progress-indicator', '1280').gap);
    expect(line.left).toBe('calc(100% + 4px)');
    expect(4 + parseFloat(line.width)).toBeLessThan(gap);
  });

  it('gives that line the colour of the step it follows', () => {
    expect(style(TRAINING, '.progress-completed .step-connector', '1280')['background-color']).toBe('var(--green)');
    expect(style(TRAINING, '.progress-current .step-connector', '1280')['background-color']).toBe('var(--cyan)');
  });
});

describe.each(['1280', '320'])('setup wizard at %s px', (width) => {
  const BEFORE = '.wizard-progress-step:not(:first-child)::before';
  const AFTER = '.wizard-progress-step:not(:last-child)::after';

  it('stops both halves of the line short of the circles', () => {
    const clear = 'calc(50% + var(--circle) / 2 + var(--line-clear))';
    expect(style(SETUP, BEFORE, width).right).toBe(clear);
    expect(style(SETUP, AFTER, width).left).toBe(clear);
    expect(parseFloat(style(SETUP, '.wizard-progress-bar', width)['--line-clear'])).toBeGreaterThan(0);
  });

  it('sizes the circles from the same length as the line', () => {
    const circle = style(SETUP, '.step-circle', width);
    expect([circle.width, circle.height]).toEqual(['var(--circle)', 'var(--circle)']);
  });

  it('sets the step names small enough to stand beside each other', () => {
    expect(style(SETUP, '.step-label', width)['font-size']).toBe(width === '320' ? 'var(--fs-2xs)' : 'var(--fs-md)');
  });

  it('colours both halves after a completed step', () => {
    for (const selector of ['.wizard-progress-step.completed:not(:last-child)::after',
      '.wizard-progress-step.completed + .wizard-progress-step::before']) {
      expect(style(SETUP, selector, width).background).toBe('var(--cyan)');
    }
  });
});
