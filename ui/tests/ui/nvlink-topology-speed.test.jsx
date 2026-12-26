// The link speed is not measured, so the Loadout diagram names the bridges
// without one.
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

describe('Loadout > NVLink topology', () => {
  it('claims no link speed, in the drawing or its description', async () => {
    const { container } = await renderPage('/loadout');
    const diagram = container.querySelector('.nvlink-svg');
    expect([...diagram.querySelectorAll('.bridge-label')].map((el) => el.textContent)).toEqual(['Bridge A', 'Bridge B']);
    expect(`${diagram.textContent} ${diagram.getAttribute('aria-label')}`).not.toMatch(/GB\/s|56\.25/);
  });
});
