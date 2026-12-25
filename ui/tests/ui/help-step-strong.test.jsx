// A <strong> inside a numbered help step was displayed as a block, so a button
// name in mid-sentence split the sentence over three lines. Only a step's title
// (.help-step-title) is a block; jsdom does no layout, so check the markup.
import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HelpAdmin } from '../../src/components/help/sections/HelpAdmin';
import { HelpExpose } from '../../src/components/help/sections/HelpExpose';
import { HelpLoadout } from '../../src/components/help/sections/HelpLoadout';
import { HelpMonitor } from '../../src/components/help/sections/HelpMonitor';
import { HelpResources } from '../../src/components/help/sections/HelpResources';
import { HelpTools } from '../../src/components/help/sections/HelpTools';
import { HelpTraining } from '../../src/components/help/sections/HelpTraining';
import { HelpVoice } from '../../src/components/help/sections/HelpVoice';

const sections = {
  HelpAdmin, HelpExpose, HelpLoadout, HelpMonitor, HelpResources, HelpTools, HelpTraining, HelpVoice,
};

// A title is the very first thing in its step: no element and no text before it.
const opensStep = (el) => el.parentElement.classList.contains('help-step-body')
  && el.parentElement.firstChild === el;

afterEach(cleanup);

describe('help step titles', () => {
  it.each(Object.entries(sections))('%s marks the titles and nothing else', (_name, Section) => {
    const { container } = render(<Section />);
    for (const el of container.querySelectorAll('.help-step-body strong')) {
      expect(el.classList.contains('help-step-title'), el.textContent).toBe(opensStep(el));
    }
  });
});
