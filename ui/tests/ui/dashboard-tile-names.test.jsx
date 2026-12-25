// Long service names (authentik-postgres, dify-plugin-daemon) wrap in their
// Dashboard tile instead of being cut off with an ellipsis. jsdom does no layout,
// so this checks the styles that did the cutting.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

const style = document.createElement('style');
afterEach(() => style.remove());

describe('Dashboard tile names', () => {
  it('are not truncated', async () => {
    style.textContent = readFileSync(join(process.cwd(), 'src/components/ServiceHealthGrid.css'), 'utf8');
    document.head.append(style);
    const { container } = await renderPage('/dashboard');
    const name = container.querySelector('.service-tile-name');
    const computed = getComputedStyle(name);
    expect(computed.whiteSpace).not.toBe('nowrap');
    expect(computed.textOverflow).not.toBe('ellipsis');
    expect(computed.overflowWrap).toBe('anywhere');
  });
});
